"""A relaunch the service makes is one section a stop waits out, and its intent outlives a service that dies in it.

A relaunch closes a seat's pane and then opens a new one. A stop that ends the service between the two would leave
the seat down, with nothing said. Every relaunch the service makes runs inside ``section``, which:

- writes the intent, ``runtime/post/relaunch/<seat>.json``, before the down, naming the service that owns it;
- logs a ``relaunch`` line with phase ``begin`` before the down, and another with phase ``done`` (or ``failed``)
  after the up, so a stop in that window is never silent;
- holds a stop as a delivery does. The service's SIGTERM handler waits for the section to end, then exits, and
  ``qd``'s stop waits up to ``GRACE`` while an intent of that service is open (``held_by``).

The relaunches the service makes, and where they enter a section: a fresh start after an order
(Service.fresh_after_order), a relaunch at a request, a handoff or a renewed sign-in (Service.relaunch, kind
'relaunch'), a fresh
start after a provider refusal (refusal.relaunch), a move at a wall and a move by qd set (Service.failover and
Service.select, through Seat.failover_to), a fresh start after compactions (compaction.fresh), and the
bring-up of each seat after the ship's tmux server was lost (server_recovery).

A service that is killed inside a section leaves its intent. When ``GRACE`` runs out, the stop marks it released
and logs that (``release``). The next service finishes it once (``finish``), through Seat._up like any other
launch. It acts only on a real file, read without following a link, that names a declared seat. It acts only when
that seat is down and has no launch since the intent, and only when the intent's service is gone. It marks the
intent as finishing before the up, so a finish that is itself cut short is never tried again. That one waits for a
person, and the status line says so (``status``). law: nothing-waits-silently

A refresh (qd refresh's one act, handoff_refresh) is never finished, retried or started from its intent: a service
that ended inside it leaves the seat as it is. How far its start went is read from the seat's own start record
(start_attempt), the first start begun after its intent (_act_start): none, not yet given its go, cancelled, or given
its go. It goes only when the records prove the act over (_refresh_over), read twice under the seat's claim: its exact
old launch still runs with nothing ended or pending, or a later launch of it is up and no start of it is undecided or
unreadable. No command's
clear() removes it, and no hold the ship places does. Another start's section never replaces it: a person's relaunch,
select or staged handoff runs under it, writing and removing nothing; compaction's start and another refresh are
refused before they change anything. Until it goes the status line says what the records prove now
(_cut_short_line), and server recovery leaves the seat alone.

An intent never overrides a later word that the seat stays as it is. A person's ``qd down``, ``qd stop`` or
``qd fresh`` removes the seat's intent and logs who cleared it (``clear``). Service holds can also clear an
intent. The refusal journal keeps an uncertain relaunch intent in place. The finish leaves an intent alone
while ``hold`` names a reason: the seat declared
``up = false``, its recovery or refusal hold, a relaunch refused while its program was ending, a program still
ending, a stopped ship-server recovery, or a hold registered in ``HOLDS``. The status line names the reason.
"""

from __future__ import annotations

from contextlib import contextmanager, nullcontext
from contextvars import ContextVar
from datetime import datetime, timezone
import json
from pathlib import Path
import stat

from . import post_dir, program_holds, ship_locks, shutdown
from .harness import NAMES, resume_target
from .ship import ShipError

# The bound a stop waits for a relaunch, from the stop's signal. Measured on the crew (15 Nov), a fresh start's up
# took 6 to 15 s after its down had closed the pane, and the down itself ended at once for an idle seat. 30 s is
# twice the slowest of those ups, with room for a down that ends within a few seconds. It is also the bound a stop
# already waits for a delivery, so a sync's stop is never held longer than it could already be held. A section
# still open at the bound is taken as hung. The stop then kills the service, and its intent is left for the next.
GRACE = 30.0
LIMIT = 4096  # an intent is a few hundred bytes; a larger file is not one
RELAUNCHING, RELEASED, FINISHING, FAILED = 'relaunching', 'released', 'finishing', 'failed'
RESTING = 'resting-failover'
PROGRAM_RELEASE = 'release-move'
REFRESH = 'refresh'  # qd refresh's one act (handoff_refresh): never finished by a service, never retried
# A refresh cut short, by what the records prove of its old program (_cut_short_line). None of these is approved yet.
REFRESH_REFUSES = ('{seat}: its fresh start on a refresh request was cut short, so no other start is made for it; '
                   'nothing was changed')
CUT_SHORT = ('{seat}: its fresh start was cut short; it is not known whether its program was ended; check its state '
             'before it is started again: a plain qd up or qd restart may bring back its old conversation')
# Each says only what the records prove NOW, whatever was done since the cut (qd down, qd up, a later start).
CUT_SHORT_RUNS = ('{seat}: its fresh start was cut short; its program still runs; check its state before anything '
                  'else is done to it')
CUT_SHORT_ENDED = ('{seat}: its fresh start was cut short, and its program has ended; check its state before it is '
                   'started again: a plain qd up or qd restart may bring back its old conversation')
CUT_SHORT_ENDED_NO_PIN = ('{seat}: its fresh start was cut short, and its program has ended; check its state before '
                          'it is started again')
# Not 'no program of that start runs yet': only the process that began a start gives it its 'go' (Seat._go, in its
# own _up), and the act's own service is gone once this shows; but where that service died before its start began, the
# first start after the intent is a person's, whose own live process may still give it its 'go'.
CUT_SHORT_STARTING = ('{seat}: its fresh start was cut short; a start of it is recorded but not yet given its go, '
                      'so its new program may be starting; check its state before it is started again')
CUT_SHORT_NEW_DOWN = ('{seat}: its fresh start was cut short; a later start of it is not running; check its state '
                      'before it is started again')
AUTOMATIC_OUTCOME_UNKNOWN = 'automatic transition outcome unknown'
KINDS = frozenset({'after-order', 'relaunch', 'refusal', 'failover', 'select', 'compaction',
                   'server-recovery', 'exit-recovery', 'fresh-handoff', RESTING, REFRESH, PROGRAM_RELEASE})
ROUTING = frozenset({'after-order', 'relaunch', 'refusal', 'fresh-handoff'})
_active = ContextVar('relaunch_intent', default=None)
# The counted successor's section alone: (seat, its first intent as written, its latest own write), each an
# independent snapshot that no later change of the active intent reaches. None on every other path.
_counted = ContextVar('relaunch_intent_counted', default=None)
_selection = ContextVar('relaunch_pool_selection', default=None)


# A hold that keeps a seat down, added later, registers a reader here: seat -> reason or None. Its writer calls
# clear() when it places the hold, so an intent never brings the seat up against it.
HOLDS: list = []


def folder(runtime) -> Path:
    return Path(runtime) / 'post' / 'relaunch'


def path(runtime, seat: str) -> Path:
    return folder(runtime) / f'{seat}.json'


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _log(runtime, event: str, **data) -> None:
    """A line in the service's log, written as the service writes its own: for the stop, which is not the service."""
    log = Path(runtime) / 'log' / 'service.jsonl'
    log.parent.mkdir(parents=True, exist_ok=True)
    with log.open('a') as stream:
        stream.write(json.dumps({'at': datetime.now().astimezone().isoformat(timespec='seconds'),
                                 'event': event, **data}) + '\n')


def _controller(runtime):
    """The running service's stop controller for this ship, or None: a person's qd, a check or a test."""
    controller = shutdown._controller
    if controller is None or Path(controller.runtime) != Path(runtime):
        return None
    return controller


def _write(runtime, data: dict) -> None:
    post_dir.ensure_directory(folder(runtime))
    post_dir.replace_bytes(path(runtime, data['seat']), (json.dumps(data) + '\n').encode())


def _remove_owned(runtime, seat: str, owned: dict) -> None:
    """The counted successor's own cleanup: under the intent lock, remove the intent only where it is still exactly
    the one this section last wrote. Anything else there, changed or unreadable, is left byte for byte."""
    with _intent_lock(runtime, seat):
        try:
            current = read(runtime, path(runtime, seat).name, {seat})
        except FileNotFoundError:
            return
        except Exception:
            return  # unreadable: kept as it is
        if _strictly_equal(current, owned):
            _remove(runtime, seat)


def _remove(runtime, seat: str) -> None:
    try:
        post_dir.remove(path(runtime, seat))
    except FileNotFoundError:
        pass


def _owner_valid(owner) -> bool:
    return (isinstance(owner, dict) and type(owner.get('pid')) is int and owner['pid'] > 0
            and isinstance(owner.get('start'), str) and bool(owner['start']))


def _destination_valid(destination) -> bool:
    return (isinstance(destination, dict) and destination.keys() == {'pool', 'harness'}
            and all(isinstance(value, str) and bool(value) for value in destination.values()))


def _target_valid(target) -> bool:
    return (isinstance(target, dict) and target.keys() == {'id', 'record'}
            and all(isinstance(value, str) and bool(value) for value in target.values())
            and Path(target['record']).is_absolute())


def read(runtime, name: str, seats) -> dict:
    """One intent, by its file name, read without following a link and checked whole; ShipError says why not.

    ``seats`` are the ship's declared seat names: an intent for any other name is refused and never acted on.
    """
    if not name.endswith('.json') or name[:-5] not in seats:
        raise ShipError(f'relaunch intent {name}: not a declared seat; refused, never launched')
    try:
        raw = post_dir.read_bytes(folder(runtime) / name, limit=LIMIT)
        data = json.loads(raw)
    except ShipError as error:
        raise ShipError(f'relaunch intent {name}: {error}; refused') from None
    except (OSError, ValueError) as error:
        raise ShipError(f'relaunch intent {name}: unreadable ({type(error).__name__}); refused') from None
    from . import signed_out
    if (not isinstance(data, dict) or data.get('version') != 1 or data.get('seat') != name[:-5]
            or data.get('kind') not in KINDS or type(data.get('resume')) is not bool
            or type(data.get('needs_destination', False)) is not bool
            or ('destination' in data and not _destination_valid(data['destination']))
            or type(data.get('explicit_act', False)) is not bool
            or type(data.get('pool_once', False)) is not bool
            or (data.get('departure') not in (None, 'limit', 'safeguard')
                and not signed_out.valid_observation(data['departure']))
            or data.get('source_program') not in (None, *NAMES)
            or data.get('program_hold_destination') not in (None, *NAMES)
            # An explicit pool names its recorded destination's pool. Where that destination is gone, the intent is
            # still read, so that the finisher refuses it in its own words; the marker alone launches nothing.
            or ('explicit_pool' in data and (not data.get('explicit_act')
                                             or not isinstance(data['explicit_pool'], str) or not data['explicit_pool']
                                             or ('destination' in data
                                                 and data['explicit_pool'] != data['destination']['pool'])))
            or ('target' in data and not (data['resume'] and _target_valid(data['target'])))
            or not isinstance(data.get('at'), str) or not _owner_valid(data.get('owner'))
            or data.get('phase') not in (RELAUNCHING, RELEASED, FINISHING, FAILED)
            or ('operation' in data and (data['kind'] != PROGRAM_RELEASE
                                         or not isinstance(data['operation'], str) or not data['operation']))
            or not (data.get('before') is None or isinstance(data.get('before'), str))):
        raise ShipError(f'relaunch intent {name}: not an intent this service wrote; refused')
    try:
        datetime.fromisoformat(data['at'])
    except ValueError:
        raise ShipError(f'relaunch intent {name}: its time is unreadable; refused') from None
    if 'spent' in data or 'spent_digest' in data:
        from . import spent_request
        if not spent_request.valid(data):
            raise ShipError(spent_request.HELD)
    return data


def _entries(runtime, declared):
    """(name, intent or None, refusal or None) for each *.json at the intents' place; [] when there is none.

    ``declared`` gives the ship's declared seat names, read only once an intent is there.
    """
    try:
        children = post_dir.list_children(folder(runtime))
    except FileNotFoundError:
        return []
    except ShipError as error:
        return [('relaunch', None, f'relaunch intents: {error}')]
    if not any(name.endswith('.json') for name, _ in children):
        return []
    seats = set(declared())
    found = []
    for name, mode in sorted(children):
        if not name.endswith('.json'):
            continue
        if stat.S_ISLNK(mode):
            found.append((name, None, f'relaunch intent {name}: a link at its place; refused and left where it is'))
            continue
        try:
            found.append((name, read(runtime, name, seats), None))
        except ShipError as error:
            found.append((name, None, str(error)))
    return found


def clear(runtime, seat: str, who: str, *, keep_resting: bool = False, operation=None) -> bool:
    """A later word that the seat stays as it is: its intent goes, logged as cleared by ``who``. A link is left.

    A cut-short refresh's intent never goes here, whoever asks: only the service's proof that its act is over
    removes it (_refresh_left), so its warning outlives every command and hold."""
    target = path(runtime, seat)
    try:
        mode = post_dir.mode(target)
    except (OSError, ShipError):
        return False
    if mode is None or not stat.S_ISREG(mode):
        return False  # nothing to clear, or a link or other file finish() already refuses and the line names
    with _intent_lock(runtime, seat):
        try:
            data = json.loads(post_dir.read_bytes(target, limit=LIMIT))
            kind = data.get('kind')
        except (OSError, ShipError, ValueError, AttributeError):
            data, kind = {}, None
        if operation is not None and (kind != PROGRAM_RELEASE or data.get('operation') != operation):
            return False
        if keep_resting and kind == RESTING:
            return False
        if kind == REFRESH:
            return False
        try:
            post_dir.remove(target)
        except FileNotFoundError:
            return False
    _log(runtime, 'relaunch-intent', seat=seat, kind=kind, outcome='cleared', reason=f'cleared by {who}')
    return True


def clear_all(ship, who: str, *, keep_server_choices: bool = False) -> list[str]:
    """Clear for a word about the whole ship, retaining unfinished choices and resting holds at a server stop."""
    return [name for name in sorted(ship.seats) if not (keep_server_choices and pending_server_choice(ship, name))
            and clear(ship.runtime, name, who)]


def held(seat) -> str | None:
    """hold(), with a reading that fails taken as a hold: an unknown is never read as nothing holding the seat."""
    try:
        return hold(seat)
    except Exception as error:
        return f'hold unknown ({type(error).__name__})'


def hold(seat) -> str | None:
    """Why the seat must stay as it is, whatever an intent says; None when nothing holds it."""
    if getattr(seat.spec, 'up', True) is False:
        return 'declared up = false'
    from . import recovery, refusal, server_recovery
    from .seat import REFUSED_RELAUNCH
    runtime = seat.ship.runtime
    try:
        if reason := recovery.held(seat):
            return reason
    except (OSError, ShipError) as error:
        return f'recovery hold unreadable ({type(error).__name__})'
    try:
        if refusal.held_events(refusal.load(runtime, seat.name)):
            return 'its refusal hold'
    except (OSError, ShipError, refusal.JournalError, KeyError, TypeError) as error:
        return f'refusal journal unreadable ({type(error).__name__})'
    if (seat.trusted / REFUSED_RELAUNCH).exists():
        return 'a relaunch was refused while its program was ending'
    if seat.retiring() is not None:
        return 'its last program is still ending'
    try:
        if server_recovery.read(runtime)['stopped']:
            return 'ship server recovery stopped'
    except (OSError, ShipError, ValueError, KeyError):
        return 'ship server recovery state unreadable'
    from . import write_bound  # noqa: F401  registers its reader, wherever this is read
    for reader in HOLDS:
        if reason := reader(seat):
            return reason
    return None


def _needs_destination(spec, kind: str) -> bool:
    """A move may have chosen a pool not preserved by the resume flag or old selection."""
    if kind in ('server-recovery', 'exit-recovery'):
        return len(getattr(spec, 'pools', ())) > 1  # qd up chooses from tables and plain lists
    return kind in ('select', 'failover') or (kind in ROUTING and len(getattr(spec, 'pools', ())) > 1)


def _destination_required(spec, intent) -> bool:
    return intent.get('needs_destination', False) or _needs_destination(spec, intent['kind'])


def pending_server_choice(ship, name: str) -> bool:
    """Defer interrupted server choices and held moves to their per-seat intents."""
    target = path(ship.runtime, name)
    try:
        if post_dir.mode(target) is None:
            return False
        intent = read(ship.runtime, target.name, ship.seats)
    except (OSError, ShipError, TypeError):
        return True  # an unreadable intent cannot prove a new choice is safe
    return (intent['kind'] in (RESTING, REFRESH) or _automatic_failure(intent)
            or (intent['kind'] in ('server-recovery', 'exit-recovery') and
                ('destination' in intent or _destination_required(ship.seats[name], intent))))


def _automatic_failure(intent) -> bool:
    return intent['phase'] == FAILED and intent.get('error') == AUTOMATIC_OUTCOME_UNKNOWN


class Pending(ShipError):
    """An existing relaunch intent owns the outcome of this seat's transition."""


def pending(seat) -> bool:
    """A background action must leave earlier intents to finish() or a person."""
    try:
        return post_dir.mode(path(seat.ship.runtime, seat.name)) is not None
    except (OSError, ShipError):
        return True


def own(seat) -> bool:
    """Whether the seat's pending intent is the one this very section wrote for it, read again from its file."""
    active = _active.get()
    if active is None or active[0] is not seat:
        return False
    try:
        current = read(seat.ship.runtime, path(seat.ship.runtime, seat.name).name, {seat.name})
    except (OSError, ShipError, TypeError, ValueError, KeyError):
        return False
    return (current.get('owner'), current.get('at'), current.get('kind')) == (
        active[1].get('owner'), active[1].get('at'), active[1].get('kind'))


def _strictly_equal(left, right) -> bool:
    """Equal, and of the same native type at every level: True is not 1, a list is not a tuple."""
    if type(left) is not type(right):
        return False
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(_strictly_equal(left[key], right[key]) for key in left)
    if isinstance(left, list):
        return len(left) == len(right) and all(_strictly_equal(a, b) for a, b in zip(left, right))
    return left == right


def acting_own_intent(seat):
    """The intent of the relaunch section active in this context for ``seat``, where the seat's intent read again
    from its file is that section's own latest write (its first, or record_destination's update of it, keeping the
    first's identity: version, seat, kind, at, owner, before and source program), field for field and type for type: the service's own relaunch (kind relaunch,
    a fresh start, still relaunching), written by the running service's controller, before the launch it ends, and
    under the seat's lifecycle claim held in this context. None otherwise. A proof for one exception alone
    (handoff_refresh._open_use): own() keeps its three fields for its other callers."""
    from . import lifecycle
    active, counted = _active.get(), _counted.get()
    if active is None or active[0] is not seat or counted is None or counted[0] is not seat:
        return None
    first, intent = counted[1], counted[2]  # independent snapshots: its first write and its latest own write
    if any(not _strictly_equal(first.get(key), intent.get(key)) for key in (
            'version', 'seat', 'kind', 'at', 'owner', 'before', 'source_program')):
        return None
    try:
        runtime = seat.ship.runtime
        controller = _controller(runtime)
        launched = seat.launched()
        current = read(runtime, path(runtime, seat.name).name, {seat.name})
    except Exception:
        return None
    if (controller is None or launched is None or not lifecycle.held_here(runtime, seat.name)
            or not _strictly_equal(current, intent)):
        return None
    if (intent.get('kind') != 'relaunch' or intent.get('resume') is not False or intent.get('phase') != RELAUNCHING
            or not isinstance(intent.get('before'), str) or intent['before'] != launched.at
            or not _owner_valid(intent.get('owner')) or intent['owner'] != controller.owner):
        return None
    return intent


def own_intent_state(seat) -> str | None:
    """The counted successor's own intent as the section active in this context last wrote it, read again now: None
    where no counted section of this seat wrote one here (every other path, and a section with no controller);
    otherwise 'intact' only where the file equals its latest own write type for type, else 'gone', 'unreadable' or
    'changed'. Any error reading it is 'unreadable', never 'intact'."""
    counted = _counted.get()
    if counted is None or counted[0] is not seat:
        return None
    runtime = seat.ship.runtime
    try:
        if post_dir.mode(path(runtime, seat.name)) is None:
            return 'gone'
        current = read(runtime, path(runtime, seat.name).name, {seat.name})
    except Exception:
        return 'unreadable'
    return 'intact' if _strictly_equal(current, counted[2]) else 'changed'


def own_intent_lost(seat) -> bool:
    """Whether the counted successor's section active in this context wrote its intent and that file is now gone. False
    on every other path, a section with no controller included, which never wrote one."""
    counted = _counted.get()
    if counted is None or counted[0] is not seat:
        return False
    try:
        return post_dir.mode(path(seat.ship.runtime, seat.name)) is None
    except (OSError, ShipError):
        return False  # present but unreadable: not lost, and its proof fails on its own


def pending_resting(runtime, name: str) -> bool:
    target = path(runtime, name)
    try:
        return post_dir.mode(target) is not None and read(runtime, target.name, {name})['kind'] == RESTING
    except (OSError, ShipError):
        return False  # status reports unreadable intents separately


def _intent_lock(runtime, seat):
    return ship_locks.held(ship_locks.path(runtime, 'relaunch', f'{seat}.lock'), f'{seat}: relaunch intent')


def _hold_resting(runtime, intent):
    seat = intent['seat']
    target = path(runtime, seat)
    with _intent_lock(runtime, seat):
        if post_dir.mode(target) is None:
            return  # a person's later word cleared it
        current = read(runtime, target.name, {seat})
        if (current['kind'] == RESTING and current['phase'] != FAILED
                and current['owner'] == intent['owner'] and current['at'] == intent['at']):
            _write(runtime, {**current, 'phase': FAILED})


def record_destination(seat, resume: bool, *, pool: str | None = None, harness: str | None = None,
                       target: resume_target.Target | None = None, explicit: bool = False) -> None:
    """Record the chosen pool and actual resume mode under the caller's lifecycle claim, before retirement."""
    active = _active.get()
    if active is None or active[0] is not seat:
        return  # an ordinary launch, outside this seat's service transaction
    _, intent = active
    destination = {'pool': pool if pool is not None else seat.pool.name,
                   'harness': harness if harness is not None else seat.spec.harness}
    runtime = seat.ship.runtime
    name = path(runtime, seat.name).name
    counted = _counted.get()
    mine = counted is not None and counted[0] is seat  # the counted successor's own section
    with _intent_lock(runtime, seat.name):
        if post_dir.mode(path(runtime, seat.name)) is None:
            if mine:
                raise ShipError(f'{seat.name}: its own relaunch intent is gone; held before retirement, not recreated')
            return  # a person's later word cleared it
        current = read(runtime, name, {seat.name})
        if mine and not _strictly_equal(current, counted[2]):
            raise ShipError(f'{seat.name}: its own relaunch intent changed before its destination was recorded; held')
        if current != intent:
            raise ShipError(f'{seat.name}: relaunch intent changed before its destination was recorded')
        current.update(destination=destination, resume=resume)
        reason = departure_reason(seat, destination['pool'])
        if reason:
            current['departure'] = reason
        else:
            current.pop('departure', None)
        if one_launch(seat, destination['pool']):
            current['pool_once'] = True
        else:
            current.pop('pool_once', None)
        if explicit or explicit_pool(seat, destination['pool']) is not None:
            current.update(explicit_act=True, explicit_pool=destination['pool'])
        else:
            current.pop('explicit_pool', None)
        if target is not None:
            current['target'] = dict(id=target.id, record=str(target.record))
        else:
            current.pop('target', None)
        if getattr(seat, '_spent_request', None):
            from . import spent_request
            spent_request.bind(seat, current)
        _write(runtime, current)
        if mine:
            _counted.set((seat, counted[1], json.loads(json.dumps(current))))  # exactly what it wrote, never re-read
        intent.update(current)


def spent_intent(seat):
    """Only the exact destination and report written by this transition, still on file."""
    from . import spent_request
    active = _active.get()
    if active is not None and active[0] is seat:
        intent = active[1]
        current = read(seat.ship.runtime, path(seat.ship.runtime, seat.name).name, {seat.name})
        if (_strictly_equal(current, intent) and current.get('spent', {}).get('source') == seat._spent_request):
            return current
    raise ShipError(spent_request.HELD)


def destination_recorded(seat) -> bool:
    active = _active.get()
    return active is not None and active[0] is seat and 'destination' in active[1]


@contextmanager
def selecting_pool(seat, pool, *, once=False, departure=None, target=None):
    token = _selection.set((seat, pool, once, departure, target or pool))
    try:
        yield
    finally:
        _selection.reset(token)


def explicit_pool(seat, pool: str) -> str | None:
    """The operator's choice applies only to the launch being built for this seat and pool."""
    selection = _selection.get()
    return pool if selection and selection[:2] == (seat, pool) else None


def one_launch(seat, pool):
    selection = _selection.get()
    return selection is not None and selection[:3] == (seat, pool, True)


def departure_reason(seat, pool):
    selection = _selection.get()
    if selection and selection[0] is seat and selection[4] == pool:
        return selection[3]


@contextmanager
def section(service, seat, kind: str, *, resume, selected_pool=None, pool_once=False, automatic=False, explicit=False,
            operation=None, counted_successor=False, departure=None, departure_pool=None):
    from . import resting_failover
    with (resting_failover.reading_pass(), selecting_pool(
            seat, selected_pool, once=pool_once, departure=departure, target=departure_pool),
          program_holds.explicit_act(seat, explicit=explicit or kind in ('relaunch', 'select')),
          _section(service, seat, kind, resume=resume, automatic=automatic, operation=operation,
                   counted_successor=counted_successor)):
        yield


@contextmanager
def _section(service, seat, kind: str, *, resume, automatic, operation=None, counted_successor=False):
    """One relaunch of ``seat``: intent and log line before the down, log line after the up, a stop held between.

    Outside a running service the hold check still applies, without a service intent. ``resume`` is the
    initial resume mode: a bool, or a callable read only when the intent is written. A seat that selects a
    destination records its effective mode and destination before retirement. ``service`` logs the lines; without
    one they go to the service's log directly. Automatic callers leave an existing intent alone and
    keep a failed intent when retirement may have begun. ``counted_successor``: the service's own counted fresh start,
    which writes its intent only where none stands: any earlier intent, or one that cannot be read, holds it before
    anything is replaced, and that intent stays exactly as it was.
    """
    from . import resting_failover
    controller = _controller(seat.ship.runtime) if shutdown._controller is not None else None
    if controller is None:
        if automatic and pending(seat):
            raise Pending(f'{seat.name}: a relaunch intent is pending')
        if kind != RESTING:
            resting_failover.require_clear(seat)
        yield
        return
    runtime = seat.ship.runtime
    log = service.log if service is not None else (lambda event, **data: _log(runtime, event, **data))
    if controller.requested and not (controller.delivering or controller.relaunching):
        raise SystemExit(0)  # a stop already asked: nothing new is started
    previous = controller.relaunching
    controller.relaunching = True  # from here the handler holds a stop until the section ends
    cleaned = False  # the section ended done and its own cleanup ran to its end (below)
    try:
        with _intent_lock(runtime, seat.name):
            if automatic and pending(seat):
                raise Pending(f'{seat.name}: a relaunch intent is pending')
            if counted_successor and pending(seat):
                # Read under the lock just before the write: an earlier intent (a refresh's included) or an unreadable
                # one is never replaced by the counted start, whose own intent alone may later be proved its own.
                raise Pending(f'{seat.name}: an earlier relaunch intent is pending; the counted fresh start holds and '
                              'leaves it unchanged')
            under_refresh = _refresh_intent(runtime, seat.name)
            if under_refresh and kind in ('compaction', REFRESH):
                raise ShipError(REFRESH_REFUSES.format(seat=seat.name))  # before anything changes
            if kind != RESTING:
                resting_failover.require_clear(seat)
            elif pending_resting(runtime, seat.name):
                raise resting_failover.Held(f'{seat.name}: {resting_failover.reason(seat, resting_failover.Hold.HELD)}')
            intent = None if under_refresh else _new_intent(seat, kind, resume, controller)
            if intent is not None:
                if operation is not None:
                    intent['operation'] = operation
                _write(runtime, intent)
        if intent is None:
            # A person's start under a cut-short refresh's intent: it writes and removes nothing, so that intent and
            # its warning stay, and no service finishes this start if it is cut short (record_destination: no intent).
            log('relaunch', seat=seat.name, kind=kind, phase='begin', under=REFRESH)
            try:
                yield
            except BaseException as error:
                log('relaunch', seat=seat.name, kind=kind, phase=f'failed: {type(error).__name__}', under=REFRESH)
                raise
            log('relaunch', seat=seat.name, kind=kind, phase='done', under=REFRESH)
            return
        log('relaunch', seat=seat.name, kind=kind, phase='begin')
        outcome = 'failed'
        retain = False
        active = _active.set((seat, intent))
        counted = (_counted.set((seat, json.loads(json.dumps(intent)), json.loads(json.dumps(intent))))
                   if counted_successor else None)
        try:
            yield
            outcome = 'done'
        except BaseException as error:
            outcome = f'failed: {type(error).__name__}'
            if kind == RESTING:
                _hold_resting(runtime, intent)
            elif kind == REFRESH and _act_start(seat, intent) in ('undecided', 'unreadable'):
                retain = True  # its start is not decided or cannot be read: the warning must stay
            elif automatic or 'spent' in intent:
                retain = True
                if not isinstance(error, Exception):
                    # An interruption leaves the original intent for the next service to finish once.
                    outcome = f'interrupted: {type(error).__name__}'
                else:
                    # An action error after recording a destination may have retired the source.
                    # On an unreadable journal, leave the existing evidence in place as well.
                    with _intent_lock(runtime, seat.name):
                        if pending(seat):
                            current = read(runtime, path(runtime, seat.name).name, {seat.name})
                            if current == intent:
                                if 'destination' in current:
                                    _write(runtime, {**current, 'phase': FAILED, 'error': AUTOMATIC_OUTCOME_UNKNOWN})
                                else:
                                    retain = False
            raise
        finally:
            latest = _counted.get() if counted is not None else None
            _active.reset(active)
            if counted is not None:
                _counted.reset(counted)
            if not retain and (kind != RESTING or outcome == 'done'):
                if operation is None and counted_successor:
                    if latest is not None and latest[0] is seat:
                        _remove_owned(runtime, seat.name, latest[2])
                elif operation is None:
                    _remove(runtime, seat.name)
                else:
                    clear(runtime, seat.name, 'completed release section', operation=operation)
            cleaned = outcome == 'done' and not retain  # reached only where the cleanup above raised nothing
            log('relaunch', seat=seat.name, kind=kind, phase=outcome)
    finally:
        if (cleaned and not previous and controller.requested and not controller.delivering
                and _intent_gone(runtime, seat.name)):
            # The outermost section that held the stop is over and left nothing to recover: a positive proof, read
            # now, never inferred from a flag or an empty reading (Stop.settle_relaunch).
            controller.settle_relaunch()
        controller.relaunching = previous
        if controller.requested and not previous and not controller.delivering:
            raise SystemExit(0)  # the stop asked during the relaunch takes effect now that the seat is up


def _intent_gone(runtime, seat: str) -> bool:
    """Whether this seat's intent is positively absent: missing by name, never a read that failed."""
    try:
        return post_dir.mode(path(runtime, seat)) is None
    except (OSError, ShipError):
        return False


def _new_intent(seat, kind, resume, controller) -> dict:
    from .record_owner import launch_reader

    launched = seat.launched()
    intent = dict(version=1, seat=seat.name, kind=kind, resume=bool(resume() if callable(resume) else resume),
                  at=_now(), phase=RELAUNCHING, owner=controller.owner,
                  before=launched.at if launched is not None else None,
                  explicit_act=program_holds.explicit_for(seat), source_program=launch_reader(launched))
    if _needs_destination(getattr(seat, 'spec', None), kind):
        intent['needs_destination'] = True  # even if its choices change before recovery
    return intent


def _refresh_intent(runtime, name: str) -> bool:
    """Whether the seat's intent is a refresh's, by its kind, read as a file under the intent lock."""
    try:
        if post_dir.mode(path(runtime, name)) is None:
            return False
        return json.loads(post_dir.read_bytes(path(runtime, name), limit=LIMIT)).get('kind') == REFRESH
    except (OSError, ShipError, ValueError, AttributeError):
        return False


def _act_start(seat, intent) -> str:
    """How far a refresh's own start went, from the seat's start records (start_attempt): the first start begun after
    its intent. 'none' when no start was begun since (no window of the act opened); else that start's 'undecided',
    'cancel' (no program of it ever started) or 'go' (its launch record decides); 'unreadable' when it cannot be read."""
    from . import start_attempt
    try:
        since = datetime.fromisoformat(intent['at'])
        own = []
        for attempt in start_attempt.every(seat.trusted):
            made = attempt.attempt()
            if made is None:
                continue  # never named in 'latest': its window never opened
            begun = datetime.fromisoformat(made['at'])
            if begun >= since:
                own.append((begun, attempt))
        if not own:
            return 'none'
        decision = min(own, key=lambda found: found[0])[1].decision()
        return 'undecided' if decision is None else decision['word']
    except (start_attempt.Damaged, OSError, KeyError, TypeError, ValueError, AttributeError):
        return 'unreadable'


def held_by(runtime, owner) -> list[str]:
    """The seats whose relaunch the service ``owner`` has open: the stop waits for these, up to GRACE."""
    if owner is None:
        return []
    try:
        children = post_dir.list_children(folder(runtime))
    except (OSError, ShipError):
        return []
    held = []
    for name, mode in sorted(children):
        if not name.endswith('.json') or not stat.S_ISREG(mode):
            continue
        try:
            data = json.loads(post_dir.read_bytes(folder(runtime) / name, limit=LIMIT))
        except (OSError, ShipError, ValueError):
            continue
        if isinstance(data, dict) and data.get('owner') == owner and data.get('phase') == RELAUNCHING:
            held.append(name[:-5])
    return held


def release(runtime, owner) -> list[str]:
    """After the stop killed ``owner`` at GRACE: its open intents are marked released and logged, for the next."""
    released = []
    for seat in held_by(runtime, owner):
        try:
            data = json.loads(post_dir.read_bytes(path(runtime, seat), limit=LIMIT))
            data.update(phase=RELEASED, released_at=_now())
            _write(runtime, data)
        except (OSError, ShipError, ValueError):
            continue
        next_step = (f'it needs a human (qd up {seat})' if data.get('kind') == RESTING else
                     'no service finishes it; check its state before anything is started' if data.get('kind') == REFRESH
                     else 'the next service finishes its up')
        _log(runtime, 'relaunch-released', seat=seat, kind=data.get('kind'), pid=owner.get('pid'),
             detail=f'the stop waited {GRACE:g}s for the relaunch and killed the service; {next_step}')
        released.append(seat)
    return released


def _gone(owner) -> bool:
    return shutdown.process_gone(owner)


def _had_up(seat, data) -> bool:
    """Whether the seat has a launch made after the intent: the up it named has happened."""
    launched = seat.launched()
    if launched is None or launched.at == data['before']:
        return False
    try:
        return datetime.fromisoformat(launched.at) >= datetime.fromisoformat(data['at'])
    except (TypeError, ValueError):
        return False


def _cut_short_line(seat, data) -> str | None:
    """The one true line, now, for a cut-short refresh, from its records; None once its act is proved over.

    Its own start decides first (_act_start): not yet given its go, its new program may be starting; unreadable, nothing
    is known. Otherwise no program of it runs without its go, and the records now speak: its old launch still on file,
    none (its program's end proved by its retirement), or a later one."""
    from . import trusted_files
    from .seat import REFUSED_RELAUNCH, process_alive
    words = CUT_SHORT
    try:
        if seat is None:
            return words.format(seat=data['seat'])
        start = _act_start(seat, data)
        if start == 'undecided':
            return CUT_SHORT_STARTING.format(seat=data['seat'])
        if start == 'unreadable':
            return words.format(seat=data['seat'])
        launched = seat.launched()
        if launched is not None and launched.at == data['before']:  # its old launch is still on file
            if (seat.retiring() is None and not (seat.trusted / REFUSED_RELAUNCH).exists() and launched.start
                    and process_alive(launched.pid, launched.start) and seat.is_up):
                words = CUT_SHORT_RUNS
        elif launched is None:
            if data['before'] is not None:
                # A launch goes only once its program's end is proved (Seat._finish_retirement, and qd down's own);
                # its own start was cancelled or never begun, so no program of it ran. A pin still there names the
                # old conversation, which a plain qd up or qd restart may resume.
                pinned = (seat.trusted / trusted_files.RECORD).exists()
                words = CUT_SHORT_ENDED if pinned else CUT_SHORT_ENDED_NO_PIN
        elif datetime.fromisoformat(launched.at) > datetime.fromisoformat(data['at']):  # a later launch on file
            if launched.start and process_alive(launched.pid, launched.start) and seat.is_up:
                return None
            words = CUT_SHORT_NEW_DOWN
    except Exception:
        words = CUT_SHORT
    return words.format(seat=data['seat'])


def _refresh_left(service, name: str, data: dict) -> None:
    """A refresh's intent left by a service that ended inside its act. It is never finished and never retried, and
    nothing is started for it. It is removed only when the records prove the act over (_refresh_over), read twice
    under the seat's claim from the same unchanged intent, use and launch; otherwise it stays, and says so."""
    from . import lifecycle
    runtime = service.ship.runtime
    kept = getattr(service, 'refresh_kept', None)
    if kept is None:
        kept = service.refresh_kept = set()
    try:
        seat = service.seat(data['seat'])
        with seat._lifecycle(automatic=True):
            first = _refresh_reading(runtime, name, seat)
            over = first is not None and first[0] == data and _refresh_over(seat, *first)
            if over and _refresh_reading(runtime, name, seat) == first:
                _remove(runtime, seat.name)
                service.log('relaunch-intent', seat=seat.name, kind=REFRESH, outcome='cleared', reason=over)
                return
    except lifecycle.Busy:
        return  # another owns the seat's transition: the next pass looks again
    except Exception as error:  # an unknown is kept: the intent stays and the status line says so
        over = f'unknown ({type(error).__name__})'
    if name not in kept:
        kept.add(name)
        service.log('relaunch-intent', seat=data['seat'], kind=REFRESH, outcome='kept',
                    reason=_cut_short_line(service.seat(data['seat']), data) or 'kept')


def _refresh_reading(runtime, name: str, seat):
    """(intent, use, launch) as read now, or None if any of them cannot be read whole."""
    from . import handoff_refresh
    try:
        intent = read(runtime, name, {seat.name})
        every = handoff_refresh.records(runtime)
        launched = seat.launched()
    except (OSError, ShipError, ValueError, TypeError):
        return None
    if any(use.get('phase') == 'unknown' for use in every):
        return None  # a use that cannot be read may be this seat's: nothing proves which act this was
    uses = [use for use in every if use.get('seat') == seat.name]
    if not uses:
        return None
    try:
        use = max(uses, key=lambda use: datetime.fromisoformat(use['at']))
        if datetime.fromisoformat(use['at']) > datetime.fromisoformat(intent['at']):
            return None  # a later use than this intent: changed
    except (TypeError, ValueError):
        return None
    return intent, use, launched


def _refresh_over(seat, intent, use, launched) -> str | None:
    """Why the act is proved over, or None. Either its exact old launch still runs, nothing of a stop or start
    under way and nothing pending for the seat; or a later launch, recorded whole and up, followed this act."""
    from . import compaction, jail_end
    from .seat import process_alive, REFUSED_RELAUNCH
    if _act_start(seat, intent) in ('undecided', 'unreadable'):
        return None  # its own start may yet go, or cannot be read: nothing is proved over
    if launched is None or launched.start is None or not process_alive(launched.pid, launched.start):
        return None
    if hold(seat) is not None or seat.retiring() is not None or jail_end.held(seat.trusted) is not None:
        return None
    if (seat.trusted / REFUSED_RELAUNCH).exists() or not seat.is_up:
        return None
    key = compaction.key_for(launched)
    if launched.at == intent['before'] and key == use.get('launch'):
        from . import fresh_handoff
        runtime = seat.ship.runtime
        if (compaction.lifecycle_pending(runtime, seat.name) or fresh_handoff.active(runtime, seat.name)
                or _pending_request(seat)):
            return None  # the same pending starts the act itself refuses on
        return 'its old launch still runs, with nothing ended'
    try:
        later = datetime.fromisoformat(launched.at) > datetime.fromisoformat(intent['at'])
    except (TypeError, ValueError):
        return None
    if later and launched.at != intent['before'] and key != use.get('launch'):
        return 'a later launch of it is up'
    return None


def _pending_request(seat) -> bool:
    from . import request_queue
    try:
        return bool(request_queue.pending(seat.ship.runtime, seat.name))
    except Exception:
        return True


def finish(service) -> None:
    """Each intent a gone service left: finished once through Seat._up, cleared, or held for a person; all logged."""
    from . import resting_failover
    with resting_failover.reading_pass():
        _finish(service)


def _replay_policy(runtime, data):
    # These older kinds already prove an explicit act. Compaction keeps its own pool.
    if data.get('explicit_act', data['kind'] in ('relaunch', 'select')) or data['kind'] == 'compaction':
        return program_holds.Policy(program_holds.Hold('absent'))
    return program_holds.Policy(program_holds.read(runtime, data['seat']), data.get('source_program'))


def _explicit_destination(data, pool):
    return data['kind'] == 'select' or data.get('explicit_pool') == pool


def _finish(service) -> None:
    from . import lifecycle, post, resting_failover, service_wait
    from .seat import TransitionBusy

    runtime = service.ship.runtime
    refused = getattr(service, 'relaunch_refused', None)
    if refused is None:
        refused = service.relaunch_refused = set()
    own = getattr(_controller(runtime), 'owner', None)
    for name, data, refusal in _entries(runtime, lambda: service.ship.seats):
        service_wait.defer(service)
        if refusal is not None:
            if refusal not in refused:  # once per service; the status line keeps saying it
                refused.add(refusal)
                service.log('relaunch-intent', file=name, outcome='refused', reason=refusal)
            continue
        if data['owner'] == own or not _gone(data['owner']):
            continue  # its own service is still running: its section, not this one's
        if data['kind'] == PROGRAM_RELEASE:
            continue  # the release journal owns its exact artifact and continuation
        if data['kind'] == REFRESH:
            _refresh_left(service, name, data)  # never finished: cleared only once proved over
            continue
        seat = service.seat(data['seat'])
        if held(seat) is not None:
            continue  # a later word or a hold keeps the seat as it is; the status line names it
        try:
            # Its carriage follows a retirement, so a busy post there is not safe to skip: main's full wait.
            with seat._lifecycle(automatic=True), post.ordinary_waits():
                try:
                    current = read(runtime, name, set(service.ship.seats))
                except ShipError:
                    continue  # changed under the claim: the next pass reads it again
                if current != data:
                    continue
                if data['kind'] == RESTING:
                    _hold_resting(runtime, data)
                    continue  # a saved launch does not prove its outcome was recorded
                if data['kind'] == 'fresh-handoff':
                    _remove(runtime, seat.name)
                    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='cleared',
                                reason='the durable handoff records whether its fresh start completed')
                    continue
                from . import start_attempt
                from .seat import LaunchUnreadable
                if holds := start_attempt.settle(seat.trusted):  # the finish is a start: earlier starts settled first
                    _write(runtime, {**data, 'phase': FAILED, 'error': f'{seat.name}{holds[0]}'[:200]})
                    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='refused',
                                reason=f'{seat.name}{holds[0]}'[:200])
                    continue
                seat._drop_cancelled_launch()
                try:
                    up = seat.is_up
                except LaunchUnreadable:
                    continue  # held: a person decides, and the status line says so
                had_up = _had_up(seat, data)
                settled = (up and had_up) if _automatic_failure(data) else (up or had_up)
                if settled:
                    _remove(runtime, seat.name)
                    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='cleared',
                                reason='the seat is up' if seat.is_up else 'an up already followed it')
                    continue
                if data['phase'] in (FINISHING, FAILED) or held(seat) is not None:
                    continue  # tried once already, or held: a person decides, and the status line says so
                if resting_failover.hold_state(seat) is not resting_failover.Hold.CLEAR:
                    continue
                destination = data.get('destination')
                program = _replay_policy(runtime, data)
                if program.hold.restricts and program.source is None:
                    continue  # status gives the program hold's current reason; no finish taken
                # A surviving explicit pool was recorded with its destination: without it, refused whatever the kind.
                if destination is None and ('explicit_pool' in data
                                            or _destination_required(getattr(seat, 'spec', None), data)):
                    reason = 'its destination pool was not recorded'
                    _write(runtime, {**data, 'phase': FAILED, 'error': reason})
                    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='refused', reason=reason)
                    continue
                rechosen = (_key_rechosen(service, seat, data, destination, program=program)
                            if program.hold.restricts else _key_rechosen(service, seat, data, destination))
                if isinstance(rechosen, str):
                    if program.blocked(seat.name, destination['harness']) is not None:
                        continue  # the recorded choice is held and no alternative can launch
                    _write(runtime, {**data, 'phase': FAILED, 'error': rechosen[:200]})
                    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='refused',
                                reason=rechosen[:200])
                    continue  # left as it is and named: a person decides, and nothing loops
                if rechosen is not None:
                    destination, kept = rechosen, destination
                if program.hold.restricts:
                    selected = destination['harness'] if destination is not None else seat.spec.harness
                    if program.blocked(seat.name, selected) is not None:
                        if rechosen is not None and data.get('program_hold_destination') != selected:
                            _write(runtime, {**data, 'program_hold_destination': selected})
                        continue  # a key can give way later without spending this finish
                if rechosen is not None:
                    data['destination'] = destination
                left_by = data['owner']['pid']
                data.update(phase=FINISHING, finisher=own, finishing_at=_now())
                _write(runtime, data)  # before the up: a finish cut short is never tried twice, nor its old key
                service.log('relaunch', seat=seat.name, kind=data['kind'], phase='finish-begin', left_by=left_by)
                try:
                    saved = data.get('target')
                    expected = resume_target.Target(saved['id'], Path(saved['record'])) if saved else None
                    if destination is None:
                        resume = data['resume'] and seat.resumable()
                        target = seat._require_resume(expected=expected) if resume else None
                        proof = seat._up(resume=resume, target=target)
                    else:
                        explicit = _explicit_destination(data, destination['pool'])
                        if not explicit and (waits := _key_waits(seat, destination['pool'])):
                            raise ShipError(f"its recorded key {destination['pool']} is not replayed: {waits}")
                        if (rechosen is not None and data['resume']
                                and _same_program(seat, destination['harness']) != destination['pool']):
                            raise ShipError(left_down(kept['pool'], 'its readings changed before the start',
                                                      destination['harness']))
                        selected = destination['pool'] if explicit else None
                        from . import spent_request
                        with (selecting_pool(seat, selected, once=data.get('pool_once', False),
                                             departure=data.get('departure'), target=destination['pool']),
                              spent_request.recovering(seat, data) if 'spent' in data else nullcontext()):
                            proof = seat._up_on_recorded_pool(**destination, resume=data['resume'], expected=expected)
                    if destination is not None and not data['resume'] and data['kind'] in ('failover', 'select', 'server-recovery',
                                                                                         'exit-recovery'):
                        notice = ''
                        if 'spent' in data:
                            from . import subscription_break
                            notice = f' · {subscription_break.SPENT}'
                        service.store.new('report', 'ship', seat.name,
                                          f"Moved to pool {destination['pool']} and {resume_target.NEW_CONVERSATION}.{notice}")
                except TransitionBusy:
                    # Its post was busy before anything began: nothing was launched or ended, so the finish was not
                    # cut short. The intent goes back exactly as it was read, and the next pass finishes it.
                    _write(runtime, current)
                    service.log('relaunch', seat=seat.name, kind=data['kind'], phase='finish-waits',
                                reason='its post is busy for the moment, so nothing was ended')
                    continue
                except Exception as error:
                    if rechosen is not None and data['resume'] and isinstance(error, resume_target.Unproved):
                        error = left_down(kept['pool'], f'its conversation is not proved on {destination["pool"]}',
                                          destination['harness'])
                    data.update(phase=FAILED, error=str(error)[:200])
                    _write(runtime, data)
                    service.log('relaunch', seat=seat.name, kind=data['kind'], phase='finish-failed',
                                error=str(error)[:200])
                    continue
                _remove(runtime, seat.name)
                service.log('relaunch', seat=seat.name, kind=data['kind'], phase='finished', left_by=left_by,
                            proof=proof)
        except lifecycle.Busy:
            continue  # another owns the seat's transition: the next pass looks again


def _key_waits(seat, pool: str) -> str | None:
    """Why a recorded key may not be launched now: the shared key rule, every subscription read afresh for the model
    that would be used. The seat is down, so this is the launch's rule: only a key listed after a subscription waits
    (quota.fallback_keys). A key listed before every subscription, or on a seat that names only keys, is replayed as
    it was, and its launch door still reads its key file."""
    from . import quota
    if not quota.by_key(seat.ship.pools.get(pool)) or pool not in quota.fallback_keys(seat):
        return None
    return seat._key_admission(pool, running=False)


def _key_rechosen(service, seat, data, destination, *, program=None):
    """None: replay the recorded destination as it is. A dict: the destination chosen again by the launch order,
    because the recorded key may not be launched now. A str: why nothing may launch, the seat left as it is.

    Only a person's choice ('select', which only Service.select records, for qd set) is replayed without the rule.
    """
    if (destination is None or _explicit_destination(data, destination['pool'])
            or not (waits := _key_waits(seat, destination['pool']))):
        return None
    key, harness = destination['pool'], destination['harness']
    if data['resume']:
        # A resumed move continues its conversation or nothing: only a subscription running the same program.
        if (pool := _same_program(seat, harness)) is None:
            return left_down(key, waits, harness)
        why = f'the first subscription running {harness} not proved spent, so its conversation continues'
    else:
        try:
            # A recorded fresh start keeps its carry. A program hold uses the saved source, not today's selection.
            pool, why = seat.launch_choice() if program is None else seat.launch_choice(program=program)
        except (ShipError, OSError) as error:
            if program is not None:
                try:
                    pool, _ = seat.launch_choice(program=program_holds.Policy(program_holds.Hold('absent')))
                    alternative = seat.declaration.for_pool(pool).harness
                    if program.blocked(seat.name, alternative) is not None:
                        return {'pool': pool, 'harness': alternative}
                except (ShipError, OSError):
                    pass  # the order had no choice even without the program hold
            return f'its recorded key {key} is not replayed ({waits}), and no other choice may launch: {error}'
        harness = seat.declaration.for_pool(pool).harness
    service.log('relaunch-intent', seat=seat.name, kind=data['kind'], outcome='rechosen', key=key, pool=pool,
                reason=f'{waits}; {why}'[:200])
    return {'pool': pool, 'harness': harness}


def left_down(key: str, waits: str, harness: str) -> str:
    return (f'its recorded key {key} is not replayed ({waits}); no subscription running {harness} may continue its '
            'conversation, and no new one is started in its place')


def _same_program(seat, harness: str) -> str | None:
    """The subscription a resumed move takes in place of its recorded key, by the launch's reading rules (ii) among
    the subscriptions running that program: the first with room, else the saved one while not proved spent, else the
    first not proved spent. None: none may launch."""
    from . import keyfile, ledger, quota
    same = [name for name in quota.subscriptions(seat) if seat.declaration.for_pool(name).harness == harness
            and keyfile.usable(seat.ship.pool(name))]
    book = ledger.Ledger.reading(seat.ship.runtime / 'ledger.sqlite')
    try:
        if book is None:
            return seat._saved_name() if seat._saved_name() in same else next(iter(same), None)
        unspent = [name for name in same if not quota.proved_spent(book, name, seat)]
        saved = seat._saved_name()
        return next((name for name in same if quota.cached_open(seat.ship, book, name, seat)),
                    saved if saved in unspent else next(iter(unspent), None))
    finally:
        if book is not None:
            book.close()


def _clock(stamp) -> str:
    try:
        return datetime.fromisoformat(stamp).astimezone().strftime('%H:%M')
    except (TypeError, ValueError):
        return '?'


def status(ship, seats=None) -> list[str]:
    """The status line's words for every intent not being carried by a running service.

    ``seats``: the ship's Seat objects by name, to read a hold that keeps one down.
    """
    lines = []
    for name, data, refusal in _entries(ship.runtime, lambda: ship.seats):
        if refusal is not None:
            lines.append(refusal)
            continue
        seat = data['seat']
        if data['phase'] == RELAUNCHING and not _gone(data['owner']):
            continue  # a relaunch in progress
        if data['kind'] == REFRESH:
            if (line := _cut_short_line(seats.get(seat) if seats else None, data)) is not None:
                lines.append(line)
            continue
        if data['kind'] == RESTING:
            from . import resting_failover
            member = seats.get(seat) if seats else None
            who = 'a human'
            try:
                if (member is not None and (attempt := resting_failover.current_attempt(member)) is not None
                        and attempt.matches(member.launched())):
                    if attempt.phase == 'launched':
                        continue  # the attempt supplies the more precise status
                    if attempt.needs_desk:
                        who = 'the desk'
            except (OSError, ShipError):
                pass
            lines.append(f'{seat}: resting move outcome unknown, needs {who} (qd up {seat})')
            continue
        reason = None
        if seats and seat in seats:
            reason = held(seats[seat])
        elif getattr(ship.seats.get(seat), 'up', True) is False:
            reason = 'declared up = false'
        if reason is not None:
            lines.append(f"{seat}: relaunch intent left as it is while held: {reason}")
            continue
        if data['phase'] in (RELAUNCHING, RELEASED):
            destination = data.get('destination')
            member = seats.get(seat) if seats else None
            selected = (destination['harness'] if destination is not None
                        else getattr(getattr(member, 'spec', None), 'harness', None))
            program = _replay_policy(ship.runtime, data)
            if why := program.blocked(seat, data.get('program_hold_destination') or selected):
                lines.append(why)
                continue
            how = ('released by a stop that waited for it' if data['phase'] == RELEASED
                   else 'left by a service that ended')
            lines.append(f"{seat}: relaunch at {_clock(data.get('released_at') or data['at'])} {how}, "
                         "unfinished; the next service finishes its up")
        elif data['phase'] == FINISHING and _owner_valid(data.get('finisher')) and not _gone(data['finisher']):
            continue  # being finished now
        else:
            reason = data.get('error') or 'its finish was cut short'
            if data['resume'] and f'Use qd fresh {seat} to start a new conversation' in reason:
                lines.append(reason)
            else:
                lines.append(f"{seat}: relaunch not finished from its intent ({reason}); needs a human: qd up {seat}")
    return lines
